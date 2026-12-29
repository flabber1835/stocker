"""Max opening, approval reload, and recovery with isolated synthetic broker pages."""
from dataclasses import replace
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import aegis_delivery, aegis_paper, aegis_payments as pay, v3_broker
from stocker_batch import rc1_opening_cash, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_aegis_continuation import _advance, _args, _following, _latest, _opening, _start
from test_rc1_approval import journal

EVENT = UUID(int=8301)


def _earned(db, patch, rate="1"):
    broker, mandate, close = _start(db, patch)
    close = _following(broker, close, .375)
    ex = close.reading.next_open
    due = closing_calendar(ex).next_session(ex).date()
    term = pay.Dividend(symbol="BBB", asset=broker.assets["BBB"], session=str(ex), payable=str(due),
                        fingerprint="1"*64, rate=rate, action=EVENT)
    _advance(broker, patch)
    result = _opening(db, broker, mandate, replace(close, dividends=(term,)))
    assert result["status"] == "verified"
    right, = pay.outstanding(_latest(db, broker)[0])
    return broker, mandate, close, right


def _credit(right, day, **overrides):
    return dict(id="payment", activity_type="DIV", date=str(day), status="executed", currency="USD",
                asset_id=str(right.asset), symbol=right.symbol, net_amount=str(right.gross),
                corporate_action_id=str(right.action)) | overrides


def _observe(broker, patch, rows):
    patch.setattr(v3_broker, "observe", lambda *a, **kw: replace(
        broker.snapshot(), activity=v3_broker.capture(broker.session, rows)))


def test_unowned_defensive_notice_requires_clean_inventory_and_no_related_activity(journal, monkeypatch):
    broker, mandate, previous = _start(journal, monkeypatch, target=0.)
    close = _following(broker, previous, 0.)
    _advance(broker, monkeypatch)
    term = aegis_delivery.Notice(session=str(broker.session), symbol="AAA", asset=broker.assets["AAA"],
                                 kind="cash", rate="10", fingerprint="1"*64)
    close = replace(close, notices=(term,))
    assert set(broker.held) == {"BIL"}
    monkeypatch.setattr(aegis_delivery, "corroborate", lambda *_: pytest.fail("no owned cash exit"))
    before = broker.cash, broker.held.copy(), len(broker.accepted)
    rows = []
    _observe(broker, monkeypatch, rows)
    rows.append(dict(id="unexpected", activity_type="MA", symbol="AAA", date=str(broker.session)))
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    rows.clear()
    result = _opening(journal, broker, mandate, close)
    assert result["status"] == "verified" and result["filled"] == 0
    evidence = _latest(journal, broker)[0].saved["proposal"]["account"]["max_delivery"]
    assert evidence["unowned"] and "reference" not in evidence and "before_shares" not in evidence
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    assert before == (broker.cash, broker.held, len(broker.accepted))


@pytest.mark.parametrize("kind", ["cash", "split"])
def test_settle_delivery_with_independent_dividend_and_no_orders(journal, monkeypatch, kind):
    import test_aegis_delivery as events

    broker, mandate, prior, right = _earned(journal, monkeypatch)
    monkeypatch.setattr(events, "_start", lambda *_: (broker, mandate, prior))
    broker, mandate, close, records = events._event(journal, monkeypatch, kind)
    records.append(_credit(right, broker.session))
    broker.cash += right.gross
    expected = broker.cash, broker.held.copy(), len(broker.accepted)
    assert _opening(journal, broker, mandate, close)["filled"] == 0
    saved = _latest(journal, broker)[0].saved["proposal"]["account"]
    assert saved["max_delivery"]["notice"]["kind"] == kind and "max_rights" not in saved
    assert saved["cash_review"]["links"][0]["identifier"] == "payment"
    assert "max_gross" not in saved["cash_review"]["links"][0]
    records.reverse()
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    records[0]["id"] = "tampered"
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*_args(journal, broker, mandate, close))
    assert expected == (broker.cash, broker.held, len(broker.accepted))


def test_fractional_entitlement_zero_cents_never_funds_an_order(journal, monkeypatch):
    broker, mandate, close, right = _earned(journal, monkeypatch, rate="0.0005")
    expected = broker.cash, len(broker.accepted)
    assert 0 < right.rate * right.shares < D(".005") and right.gross == 0
    for count in (1, 0):
        close = _following(broker, close, .375)
        _advance(broker, monkeypatch)
        assert _opening(journal, broker, mandate, close)["filled"] == 0
        assert len(pay.outstanding(_latest(journal, broker)[0])) == count
        assert (broker.cash, len(broker.accepted)) == expected


def test_terminal_fractional_dividend_does_not_erase_the_verified_cash_exit(journal, monkeypatch):
    import test_aegis_delivery as events

    broker, mandate, close, rows = events._event(journal, monkeypatch, "cash", extra="0.0001")
    expected = broker.cash
    assert _opening(journal, broker, mandate, close)["filled"] == 0
    right, = pay.outstanding(_latest(journal, broker)[0])
    assert right.kind == "dividend" and right.gross == 0 and right.shares == -D(rows[0]["qty"])
    assert not pay._remaining((right,), (), closing_calendar(broker.session).next_session(broker.session).date())
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    assert broker.cash == expected


@pytest.mark.parametrize("one_review", [False, True])
def test_later_withholding_uses_prior_gross_exactly_once(journal, monkeypatch, one_review):
    broker, mandate, close, right = _earned(journal, monkeypatch)
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    expected = broker.cash + right.gross - D(".14")
    gross = _credit(right, broker.session)
    if not one_review:
        _observe(broker, monkeypatch, [gross])
        broker.cash += right.gross
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    gross_day = broker.session
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    broker.history[gross_day] += v3_broker.capture(gross_day, [gross])
    tax = _credit(right, broker.session, activity_type="DIVFT", net_amount="-0.14", id="tax")
    broker.cash = expected
    rows = [tax]
    _observe(broker, monkeypatch, rows)
    for fault in (dict(asset_id=None), dict(corporate_action_id=None), dict(corporate_action_id=str(UUID(int=93))),
                  dict(net_amount="-100"), dict(symbol="CCC"), dict(qty="10"), dict(id="payment")):
        rows[0] = dict(tax, **fault)
        with pytest.raises(PaperReadBlocked):
            _opening(journal, broker, mandate, close)
    rows[0] = tax
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    account = _latest(journal, broker)[0].saved["proposal"]["account"]
    assert "max_rights" not in account
    proof = account["cash_review"]["links"][-1]["max_gross"]
    assert proof["identifier"] == gross["id"] and proof["posted"] == str(gross_day)
    for field, bad in (("reference", "f"*64), ("identifier", "unrelated")):
        original = proof[field]
        proof[field] = bad
        with pytest.raises(PaperReadBlocked):
            rc1_opening_cash.basis(journal, rc1_targets.Account.model_validate(account))
        proof[field] = original
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    assert expected == broker.cash and len(broker.accepted) == 4
    rows[0] = dict(tax, id="new-id")
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*_args(journal, broker, mandate, close))
    close = _following(broker, close, .375)
    prior = broker.session
    _advance(broker, monkeypatch)
    broker.history[prior] += v3_broker.capture(prior, [tax])
    rows[0] = dict(tax, date=str(broker.session), id="duplicate")
    broker.cash -= D(".14")
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("code", ["DIVFT", "DIVNRA"])
def test_tax_after_quiet_approval_on_prior_page_only(journal, monkeypatch, code):
    broker, mandate, close, right = _earned(journal, monkeypatch)
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    gross_day = broker.session
    gross = _credit(right, gross_day)
    rows = [gross]
    _observe(broker, monkeypatch, rows)
    broker.cash += right.gross
    assert _opening(journal, broker, mandate, close)["status"] == "verified"

    # A quiet approval separates the original credit and the later debit.
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    broker.history[gross_day] += v3_broker.capture(gross_day, [gross])
    rows.clear()
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    selected, key = _latest(journal, broker)
    assert not pay.outstanding(selected) and not selected.saved["proposal"]["account"].get("cash_review")

    tax_day = broker.session
    tax = _credit(right, tax_day, activity_type=code, net_amount="-0.14", id="later")
    broker.cash -= D(".14")
    expected = broker.cash, len(broker.accepted)
    close = _following(broker, close, .375)
    rows.append(tax)
    evening = {}
    pay.ahead(journal, broker, v3_broker.observe(broker), close, selected, key, evening)
    _advance(broker, monkeypatch)
    rows.clear()
    for page in ([], [dict(tax, corporate_action_id=None)], [dict(tax, asset_id=None)],
                 [dict(tax, net_amount="-0.13")], [tax, dict(tax, id="another")]):
        broker.history[tax_day] = v3_broker.capture(tax_day, page)
        with pytest.raises(PaperReadBlocked):
            _opening(journal, broker, mandate, close)

    broker.history[tax_day] = v3_broker.capture(tax_day, [tax])
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    account = _latest(journal, broker)[0].saved["proposal"]["account"]
    assert account["cash_review"] == evening["cash_review"].model_dump(mode="json")
    link, = account["cash_review"]["links"]
    assert link["posted"] == str(tax_day) and link["max_gross"]["posted"] == str(gross_day)
    assert link["amount"] == "-0.14" and link["code"] == code
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    assert expected == (broker.cash, len(broker.accepted))
