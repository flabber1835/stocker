"""A posted action is a verified no-order day, never a reason to submit a broker request."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from stocker_batch import aegis_delivery as delivery, aegis_paper, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _args, _advance, _following, _latest, _opening, _start
from test_rc1_approval import journal


def test_recheck_announcements_for_newly_required_opening():
    from stocker_batch.planning import PlanningRefused
    from uuid import UUID

    day = date(2027, 1, 4)
    last = date(2026, 12, 31)
    ids = {name: NS(asset_id=UUID(int=k), session=last, symbol=name)
           for k, name in enumerate(("BIL", "AAA"), 1)}
    key = str(ids["AAA"].asset_id)
    notice = dict(fingerprint="a" * 64, due=str(day))
    with pytest.raises(PaperReadBlocked):
        delivery.notices(NS(groups={}), day, ids, {}, {key: [notice]})
    row = dict(symbol="AAA", ex_date="2027-01-01", old_rate=Decimal(1), new_rate=Decimal(2), cusip="037833100")
    terms = NS(groups={"forward_splits": [row]})
    with pytest.raises(PlanningRefused):
        delivery.notices(terms, day, ids, {})
    row.update(ex_date=str(day), cash_rate=Decimal(9))
    with pytest.raises(PaperReadBlocked):
        delivery.notices(terms, day, ids, {"AAA": {"cusip": row["cusip"]}})


def _event(journal, patch, kind, fault=None):
    broker, mandate, close = _start(journal, patch)
    close = _following(broker, close, .55 if fault == "target" else .375)
    _advance(broker, patch)
    day = str(broker.session)
    cash = kind == "cash"
    symbol = "AAA"
    asset = broker.assets[symbol]
    code = "037833100"
    source = dict(id="70aa0836-7590-42c0-ad58-ba4cb3cd1453", process_date=day)
    if cash:
        row = dict(source, acquiree_symbol=symbol, acquiree_cusip=code, rate=Decimal(50),
                   effective_date=day, payable_date=day)
        groups = {"cash_mergers": [row]}
    else:
        row = dict(source, symbol=symbol, cusip=code, ex_date=day, old_rate=Decimal(1), new_rate=Decimal(2))
        groups = {"forward_splits": [row]}
    assets = {"A": {"cusip": code if fault != "identifier" else None}}
    terms = delivery.notices(NS(groups=groups), broker.session, close.marks, assets)
    assert len(terms) == 1 and terms[0].kind == ("hold" if fault == "identifier" else kind)
    close = replace(close, notices=terms * (2 if fault == "competing" else 1))
    start = broker.held[symbol]
    if cash:
        del broker.held[symbol]
        broker.cash += start * 50
    else:
        broker.held[symbol] *= 2
    action = dict(id="paper-change", activity_type="MA" if cash else "SPLIT",
                  activity_sub_type="CMA" if cash else "FSPLIT", date=day, status="executed", symbol=symbol,
                  currency="USD", qty=str(-start if cash else start), asset_id=str(asset),
                  net_amount=str(start * 50 if cash else 0))
    if fault == "cash":
        broker.cash += Decimal(".01")
    elif fault == "shares":
        broker.held[symbol] = Decimal(".001")
    elif fault == "adjacent":
        broker.held["BBB"] += 1
    elif fault in action:
        action[fault] = "wrong"
    raw = [] if fault == "absent" else [action]
    patch.setattr(v3_broker, "observe", lambda *a, **kw: replace(
        broker.snapshot(), activity=v3_broker.capture(broker.session, raw)))
    return broker, mandate, close, raw


@pytest.mark.parametrize("kind", ["cash", "split"])
def test_reconcile_verified_delivery_and_recovery_without_any_order(journal, monkeypatch, kind):
    broker, mandate, close, raw = _event(journal, monkeypatch, kind)
    assert _opening(journal, broker, mandate, close)["filled"] == 0
    terms = _latest(journal, broker)[0].saved["proposal"]
    assert not terms["legs"] and terms["account"]["max_delivery"]["notice"]["kind"] == kind
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    raw[0]["id"] += "-changed"
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*_args(journal, broker, mandate, close))
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("fault", ["target", "identifier", "competing", "shares", "cash", "adjacent", "absent",
                                   "activity_sub_type", "status", "currency", "net_amount", "symbol", "qty", "asset_id"])
def test_no_unverified_consumption(journal, monkeypatch, fault):
    broker, mandate, close, _ = _event(journal, monkeypatch, "cash", fault)
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    assert len(broker.accepted) == 4
