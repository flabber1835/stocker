"""Synthetic PAPER activities. Earn on ex-date using broker shares, spend only confirmed cash."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_payments as pay, rc1_fractional_history, rc1_opening_cash as cash
from stocker_batch import rc1_reconcile, rc1_resolution, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_aegis_continuation import _advance, _following, _latest, _opening, _start
from test_rc1_approval import journal


ASSET, ACCOUNT, EVENT = (UUID(int=i) for i in (2, 3, 4))
DAY = date(2026, 8, 4)
PRIOR = DAY - timedelta(days=1)
DUE = DAY - timedelta(days=2)
EX = date(2026, 7, 28)


def terms(*, merger=False, **changes):
    row = dict(symbol="AAA", cusip="111111118", rate=D(".4"), foreign=False, special=False,
               process_date=str(EX), ex_date=str(EX), payable_date=str(DUE), id=str(EVENT))
    groups = dict(cash_dividends=[row | changes])
    if merger:
        groups["cash_mergers"] = [dict(acquiree_symbol="AAA", effective_date=str(EX))]
    marks = {"a": NS(symbol="AAA", asset_id=ASSET)}
    return pay.dividends(NS(groups=groups), EX, marks, {"a": dict(cusip=row["cusip"])})


def saved(*rights):
    account = dict(assets={"AAA": str(ASSET)}, max_rights=[v.model_dump(mode="json") for v in rights])
    return NS(saved=dict(proposal=dict(account=account, aegis_series="1"*64)))


def right(**changes):
    close = NS(reading=NS(next_open=EX), dividends=terms())
    item, = pay.earn(close, saved(), {"AAA": D("3.5")})
    assert item.gross == D("1.40")
    return item.model_copy(update=changes)


def receipt(day=DAY, **changes):
    return dict(activity_type="DIV", status="executed", id="income", date=str(day), symbol="AAA",
                net_amount="1.40", currency="USD", asset_id=str(ASSET)) | changes


def activity(**changes):
    return v3_broker.capture(DAY, [receipt(**changes)])[0]


def test_sleeve_requires_configured_identifier():
    from deploy import aegis_context
    name = aegis_context.SLEEVE
    row = dict(symbol=name, cusip="111111118", rate=D(".4"), foreign=False, special=False,
               process_date=str(EX), ex_date=str(EX), payable_date=str(DUE), id=str(EVENT))
    observed = NS(groups=dict(cash_dividends=[row]))
    marks = {name: NS(symbol=name, asset_id=ASSET)}
    info = {name: dict(cusip=aegis_context._CUSIPS[name])}
    assert pay.dividends(observed, EX, marks, info)[0].action is None
    row.update(info[name])
    assert pay.dividends(observed, EX, marks, info)[0].action == EVENT


def test_late_provider_id_needs_matching_supplement_and_original_terms():
    original = right(exchange_cusip="111111118")
    vendor = UUID(int=89)
    row = dict(symbol="AAA", cusip=original.exchange_cusip, ex_date=str(EX), record_date=str(EX),
               process_date=str(EX), rate=D(".4"), payable_date=str(DUE), special=True, foreign=False,
               id=str(vendor))
    payment = activity(corporate_action_id=str(vendor))
    link = pay._link([original], DAY, payment, DAY, {}, (row,))
    assert link.claim.action == original.action
    for invalid in ((), (dict(row, rate=D(".41")),), (dict(row, id=str(ASSET)),),
                    (dict(row, payable_date="2026-08-05"),), (row, row)):
        with pytest.raises(PaperReadBlocked):
            pay._link([original], DAY, payment, DAY, {}, invalid)


def test_only_owned_positions_can_earn_or_block_on_incomplete_terms():
    assert not terms(merger=True, payable_date=None)
    assert not terms(ex_date=str(PRIOR))
    close = NS(reading=NS(next_open=EX), dividends=terms(payable_date=None))
    assert not pay.earn(close, saved(), {})
    with pytest.raises(PaperReadBlocked):
        pay.earn(close, saved(), {"AAA": D(2)})
    with pytest.raises(PaperReadBlocked):
        pay.earn(NS(reading=close.reading, dividends=terms()), saved(right()), {"AAA": D(2)})


@pytest.mark.parametrize("bad", [
    dict(currency="EUR"), dict(asset_id=None), dict(asset_id=str(EVENT)), dict(net_amount="1.39"),
    dict(net_amount="NaN"), dict(status="pending"), dict(qty="1"), dict(corporate_action_id=str(ASSET)),
    dict(activity_type="MA"), dict(order_id="extraneous"), dict(created_at="9999-01-01T00:00:00+00:00"),
])
def test_receipt_requires_exact_terms_after_disposal(bad):
    with pytest.raises(PaperReadBlocked):
        pay._link([right()], DAY, activity(**bad), DAY, {})


def test_no_early_or_ambiguous_receipts_or_duplicate_components():
    v = right()
    for options in ([right(payable=DAY + timedelta(days=1))], [v, right(action=ASSET)]):
        with pytest.raises(PaperReadBlocked):
            pay._link(options, DAY, activity(), DAY, {})
    link = pay._link([v], DAY, activity(), DAY, {})
    with pytest.raises(PaperReadBlocked):
        pay._remaining([v], [link, link.model_copy(update=dict(identifier="other"))])
    with pytest.raises(PaperReadBlocked):
        pay.verify_links(saved(right(asset=ACCOUNT)), [link])
    tax = pay._link([v], DAY, activity(activity_type="DIVFT", id="tax", net_amount="-0.12"), DAY, {})
    with pytest.raises(PaperReadBlocked):
        pay._remaining([v], [tax])
    assert not pay._remaining([v], [link, tax])


@pytest.mark.parametrize("day", [PRIOR, DAY])
@pytest.mark.parametrize("merger", [True, False])
def test_late_payment_survives_disposal_and_recheck(monkeypatch, day, merger):
    selected = saved(right(kind="merger" if merger else "dividend"))
    selected.saved["proposal"]["account"]["assets"] = {}
    close = NS(reading=NS(session=PRIOR, next_open=DAY), dividends=(), marks={}, notices=())
    client = NS(account_id=ACCOUNT)
    monkeypatch.setattr(rc1_resolution, "closing", lambda *_: (D(10), {}))
    monkeypatch.setattr(rc1_fractional_history, "verified", lambda *_: None)
    history = []
    monkeypatch.setattr(rc1_reconcile, "complete", lambda *args: history.append(args[-1]))
    broker = v3_broker.Snapshot(ACCOUNT, DAY, D("10"), (), ())
    pages = {PRIOR: []}
    monkeypatch.setattr(v3_broker, "activity_history", lambda _, d: (pages[d], v3_broker.capture(d, pages[d])))
    carry = {}
    pay.collect(None, client, broker, close, selected, None, carry)
    assert "cash_review" not in carry and carry["max_rights"] == pay.outstanding(selected)
    recorded = replace(broker, cash=D("11.40"))
    with pytest.raises(PaperReadBlocked):
        pay.collect(None, client, recorded, close, selected, None, {})
    row = receipt(day)
    if merger:
        row.update(activity_type="MA", activity_sub_type="CMA", qty="0")
    if day == PRIOR:
        pages[day].append(row)
    else:
        recorded = replace(recorded, activity=v3_broker.capture(DAY, [row]))
    with pytest.raises(PaperReadBlocked):
        pay.collect(None, client, replace(recorded, cash=D("11.39")), close, selected, None, {})
    pay.collect(None, client, recorded, close, selected, None, carry)
    assert history[-1].cash == D(10) and not history[-1].activity and not carry["max_rights"]
    account = rc1_targets.Account(account=ACCOUNT, session=str(DAY), prior_equity="10",
                                  assets={}, balances={}, quotes={}, cash="11.40", **carry)
    account = rc1_targets.Account.model_validate_json(account.model_dump_json())
    pay.verify_links(selected, account.cash_review.links)
    pay.verify_rights(account, close, selected)
    cash.confirm(account, recorded.activity, client=client)
    row["extra"] = "changed after approval"
    with pytest.raises(PaperReadBlocked):
        cash.confirm(account, () if day == PRIOR else v3_broker.capture(day, [row]), client=client)


def test_journal_sale_on_ex_date_then_late_credit(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    quantity = broker.held["AAA"]
    close = _following(broker, close, .375, rotate=True)
    ex = close.reading.next_open
    due = closing_calendar(ex).next_session(ex).date()
    asset = close.marks["A"].asset_id
    term = pay.Dividend(symbol="AAA", asset=asset, session=str(ex), payable=str(due),
                        fingerprint="1"*64, rate="1", action=EVENT)
    close = replace(close, dividends=(term,))
    _advance(broker, monkeypatch)
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    assert "AAA" not in broker.held
    right, = pay.outstanding(_latest(journal, broker)[0])
    assert right.shares == quantity
    close = replace(_following(broker, close, .375), dividends=())
    _advance(broker, monkeypatch)
    assert broker.session == due and "A" not in close.marks
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    assert pay.outstanding(_latest(journal, broker)[0]) == (right,)
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    broker.cash += right.gross
    before = broker.cash
    original = broker.snapshot
    row = receipt(broker.session, asset_id=str(asset), net_amount=str(right.gross))
    items = v3_broker.capture(broker.session, [row])
    monkeypatch.setattr(broker, "snapshot", lambda: replace(original(), activity=items + original().activity))
    for _ in range(2):
        assert _opening(journal, broker, mandate, close)["status"] == "verified"
        assert not pay.outstanding(_latest(journal, broker)[0])
        assert broker.cash == before
